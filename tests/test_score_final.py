"""Checks scripts/score_final.py with made-up mail, a made-up repo and a fake model.

The real final test set can't be reached from here: conftest.py refuses to load it, and
the program that is started runs from a copy with its own list of files.
"""

import errno
import json
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inbox_guard import datasets, local_model
from inbox_guard.decision import Decision, Verdict
from inbox_guard.email_text import email_text
from inbox_guard.filters import FILTERS, uses_model
from scripts import score as tuning_script
from scripts import score_final as script
from tests.test_datasets import Corpus, mail, tar_bytes

ROOT = Path(__file__).resolve().parent.parent
WORDS = [a + b for a in "abcdefgh" for b in "abcdefgh"]
TEXT = "SECRET words that are long enough for the model to have something to read"


def git(folder, *arguments):
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    command = ["git", *identity, "-c", "commit.gpgsign=false", *arguments]
    done = subprocess.run(
        command, cwd=folder, capture_output=True, text=True, check=True
    )
    return done.stdout.strip()


def commit(folder, message="made up"):
    git(folder, "add", ".")
    git(folder, "commit", "-qm", message)


def make_corpus(folder):
    corpus = Corpus(folder)
    for label in ("good", "spam"):
        members = {
            word: mail(f"SECRET {label} {word}", f"{TEXT} {label} {word}")
            for word in WORDS
        }
        corpus.add(f"{label}.tar", tar_bytes(members), label=label, source=label)
    return corpus


class Setup:
    """A made-up repo and datasets folder, and a fake model that can go down."""

    def __init__(self, folder, monkeypatch, capfd):
        self.capfd = capfd
        self.corpus = make_corpus(folder)
        self.messages = self.corpus.test_set()
        self.repo = folder / "repo"
        self.repo.mkdir()
        (self.repo / "code.py").write_text("")
        git(self.repo, "init", "-q")
        commit(self.repo)
        self.record = self.repo / script.RECORD
        self.progress = self.corpus.root / script.PROGRESS
        self.asked = []  # what the model was given
        self.loads = 0
        self.down_after = None  # the number of questions, then `failure`
        self.failure = local_model.ModelError("SECRET")
        self.failed = False  # whether an email has met that failure
        self.breaks_on = []  # words of emails that the model always fails on
        self.broken = []

        load = datasets.load_final_test_set_to_score_once

        def load_made_up(root):
            self.loads += 1
            return load(root, self.corpus.files, self.corpus.lock)

        monkeypatch.setattr(datasets, "load_final_test_set_to_score_once", load_made_up)
        monkeypatch.setattr(datasets, "REPO", self.repo)
        monkeypatch.setattr(local_model, "THRESHOLD", 1.0)
        monkeypatch.setattr(local_model, "require_model", lambda: None)
        monkeypatch.setattr(local_model, "ollama_version", lambda: "1.0")
        monkeypatch.setattr(local_model, "confidence", self.confidence)

    def confidence(self, text):
        # An outage starts with an email. The made-up one fails after that.
        late = len(self.asked) == self.down_after
        self.failed = late and (self.failed or text != script.MADE_UP_EMAIL)
        if self.failed:
            raise self.failure
        if text == script.MADE_UP_EMAIL:
            return -5.0
        if any(words in text for words in self.breaks_on):
            self.broken.append(text)
            raise local_model.ModelError(local_model.Problem.REFUSED)
        self.asked.append(text)
        if re.search("(good|spam) [a-d]a", text):
            return None  # an unclear answer
        return 2.0 if "spam" in text else 0.0

    def run(self, *arguments, name="model"):
        code = script.main(
            [name, "--use-the-only-try", "--datasets", str(self.corpus.root)]
            + list(arguments)
        )
        self.out, self.err = self.capfd.readouterr()
        for private in ("SECRET", "example.com", str(self.corpus.root)):
            assert private not in self.out + self.err
        return code

    def refused(self, words, *arguments, **options):
        """The run is refused before the test set is read or the model is asked."""
        before = self.loads, len(self.asked), self.files()
        assert self.run(*arguments, **options) == 1
        assert self.out == ""
        assert self.err.startswith("Refused: ")
        assert len(self.err.splitlines()) == 1
        assert words in self.err
        assert (self.loads, len(self.asked), self.files()) == before
        return True

    def files(self):
        paths = self.record, self.progress
        return [path.read_bytes() if path.exists() else b"" for path in paths]

    def forget(self):
        """As if the test set had never been used. Only a made-up one can be reset."""
        self.record.unlink()
        self.progress.unlink()
        self.broken.clear()
        self.asked.clear()
        self.down_after = None

    def break_on(self, *numbers):
        """The model fails on these emails, which are numbered as they are scored."""
        texts = [m.raw.split(b"\n\n")[1].decode().strip() for m in self.messages]
        self.breaks_on = [texts[number] for number in numbers]
        return [self.messages[number].id for number in numbers]

    def saved(self):
        return [json.loads(x) for x in self.progress.read_text().splitlines()[1:]]

    def saved_errors(self):
        return [line[0] for line in self.saved() if line[2] == "ModelError"]

    def interrupt(self, after=20, *arguments, name="model"):
        self.down_after = after
        assert self.run(*arguments, name=name) == 1
        self.down_after = None


@pytest.fixture
def setup(tmp_path, monkeypatch, capfd):
    return Setup(tmp_path, monkeypatch, capfd)


# The report


def test_it_scores_all_of_the_final_test_set_and_says_so(setup):
    assert setup.run() == 0
    labels = [message.label for message in setup.messages]
    good, spam = labels.count("good"), labels.count("spam")
    assert setup.out.startswith(
        "## Filter: model\n\nSplit: FINAL TEST SET, scored once\n"
    )
    assert f"Scored: {good} good and {spam} spam" in setup.out
    assert len(setup.asked) == good + spam
    head = git(setup.repo, "rev-parse", "HEAD")
    assert setup.out.rstrip().endswith(f"commit {head[:7]}, no uncommitted changes")


def test_the_report_is_the_one_that_scoring_directly_gives(setup):
    assert setup.run("--spam-at-most", "5") == 0
    direct = tuning_script.score(setup.messages, FILTERS["model"], spam_at_most=5)
    expected = tuning_script.report(direct, "FINAL TEST SET, scored once", "model")
    assert setup.out.startswith(expected)


def test_spam_can_be_sampled_and_good_mail_never_is(setup):
    assert setup.run("--spam-at-most", "3") == 0
    good = sum(message.label == "good" for message in setup.messages)
    assert f"Scored: {good} good and 3 of " in setup.out
    assert "**This is a sample** of the spam" in setup.out
    with pytest.raises(SystemExit):
        setup.run("--good-at-most", "3")


# Refusals


@pytest.mark.parametrize("extra", [[], ["--use-the-only"], ["--yes"]])
def test_it_needs_the_whole_confirmation_option(setup, extra, capfd):
    with pytest.raises(SystemExit) as stopped:
        script.main(["model", *extra, "--datasets", str(setup.corpus.root)])
    assert stopped.value.code == 2
    assert "--use-the-only-try" in capfd.readouterr().err
    assert setup.loads == 0


def test_an_unknown_filter_is_refused(setup):
    assert setup.refused("unknown filter", name="nope")


@pytest.mark.parametrize("name", ["code.py", "new.py"])
def test_uncommitted_changes_are_refused(setup, name):
    (setup.repo / name).write_text("changed")
    assert setup.refused("uncommitted changes")


def test_code_that_git_does_not_know_is_refused(setup, monkeypatch):
    def fail(*arguments):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(tuning_script, "_git", fail)
    assert setup.refused("Git can't tell")


@pytest.mark.parametrize("name", ["model", "lists+headers+model"])
@pytest.mark.parametrize("threshold", ["inf", "-inf", "nan"])
def test_a_model_step_without_a_threshold_is_refused(
    setup, monkeypatch, name, threshold
):
    monkeypatch.setattr(local_model, "THRESHOLD", float(threshold))
    assert setup.refused("no threshold", name=name)
    assert setup.run(name="headers") == 0  # it has no model step


def test_only_the_filters_with_the_model_step_need_the_model():
    with_model = {name for name in FILTERS if uses_model(FILTERS[name])}
    assert with_model == {"model", "lists+headers+model"}


def test_a_missing_model_is_refused_before_the_test_set_is_read(setup, monkeypatch):
    def missing():
        raise local_model.ModelError(local_model.Problem.NOT_INSTALLED)

    monkeypatch.setattr(local_model, "require_model", missing)
    assert setup.run() == 1
    assert "is not installed. Run: ollama pull" in setup.err
    assert setup.loads == 0
    assert not setup.record.exists()


def test_a_broken_dataset_does_not_use_up_the_only_try(setup):
    path = setup.corpus.root / "good.tar"
    data = path.read_bytes()
    path.unlink()
    assert setup.run() == 1
    assert "good.tar is missing" in setup.err
    assert not setup.record.exists()
    path.write_bytes(data)
    assert setup.run() == 0


def test_a_missing_datasets_folder_is_refused(setup, tmp_path):
    assert setup.run("--datasets", str(tmp_path / "none")) == 1
    assert setup.err.startswith("Refused: the datasets folder is missing")
    assert not setup.record.exists()


# Once means once


def test_the_record_is_complete_before_the_first_email_is_scored(setup, monkeypatch):
    found = []

    def spy(raw):
        found.append(json.loads(setup.record.read_text()))
        return Decision(Verdict.KEEP, "")

    monkeypatch.setitem(FILTERS, "spy", spy)
    assert setup.run("--spam-at-most", "4", name="spy") == 0
    assert found[0] == {
        "date": str(script.date.today()),
        "commit": git(setup.repo, "rev-parse", "HEAD"),
        "filter": "spy",
        "spam_at_most": 4,
        "model": None,
        "ollama": None,
        "python": platform.python_version(),
    }
    assert json.loads(setup.record.read_text()) == found[0]


def test_the_record_names_the_exact_model(setup):
    assert setup.run() == 0
    assert json.loads(setup.record.read_text())["model"] == local_model.DIGEST


@pytest.mark.parametrize("finished", [True, False])
def test_another_filter_or_option_is_refused_after_the_start(setup, finished):
    setup.run() if finished else setup.interrupt()
    assert setup.refused("already used", name="lists+headers+model")
    assert setup.refused("already used", name="headers")
    assert setup.refused("already used", "--spam-at-most", "3")


def test_another_model_version_is_refused_after_the_start(setup, monkeypatch):
    setup.interrupt()
    monkeypatch.setattr(local_model, "DIGEST", "another")
    assert setup.refused("already used")


def test_a_finished_run_needs_no_model_and_no_test_set(setup, monkeypatch):
    def off(*_):
        raise local_model.ModelError(local_model.Problem.UNREACHABLE)

    assert setup.run() == 0
    first, loads = setup.out, setup.loads
    for name in ("require_model", "ollama_version", "confidence"):
        monkeypatch.setattr(local_model, name, off)
    assert setup.run() == 0
    assert (setup.out, setup.err, setup.loads) == (first, "", loads)
    assert "SECRET" not in (setup.corpus.root / script.FINISHED).read_text()


@pytest.mark.parametrize("text", [None, "", "[]", "{}", '{"progress": "x"}'])
def test_a_lost_or_odd_report_is_put_together_again(setup, text):
    assert setup.run() == 0
    first, asked = setup.out, len(setup.asked)
    finished = setup.corpus.root / script.FINISHED
    saved = finished.read_text()
    finished.unlink()
    if text is not None:
        finished.write_text(text)
    assert setup.run() == 0
    assert setup.out == first
    assert len(setup.asked) == asked
    assert finished.read_text() == saved


def test_the_report_of_an_earlier_made_up_run_is_not_shown(setup):
    assert setup.run() == 0
    setup.forget()  # but its report is still there
    setup.interrupt(5)
    assert setup.run() == 0
    assert len(setup.asked) == len(setup.messages)


def test_a_finished_run_shows_its_report_again_and_scores_nothing(setup):
    assert setup.run() == 0
    first, asked = setup.out, len(setup.asked)
    assert setup.run() == 0
    assert setup.out == first
    assert len(setup.asked) == asked


def test_removing_the_record_does_not_give_another_try(setup):
    assert setup.run() == 0
    record = setup.record.read_text()
    setup.record.unlink()
    assert setup.refused("from another checkout")  # the saved progress shows it
    setup.record.write_text(record)
    commit(setup.repo)
    git(setup.repo, "rm", "-q", script.RECORD)
    commit(setup.repo)
    setup.progress.unlink()
    assert setup.refused("Git's history")


def test_a_record_on_another_branch_counts(setup):
    git(setup.repo, "checkout", "-qb", "other")
    assert setup.run() == 0
    commit(setup.repo)
    git(setup.repo, "checkout", "-q", "-")
    assert not setup.record.exists()
    setup.progress.unlink()
    assert setup.refused("Git's history")


def test_a_record_without_its_progress_is_refused(setup):
    setup.interrupt()
    setup.progress.unlink()
    assert setup.run() == 1
    assert "isn't in this datasets folder" in setup.err
    assert setup.loads == 1


def test_damaged_files_are_refused(setup):
    setup.interrupt()
    record, progress = setup.files()
    commits = ["HEAD", "--output=x", "", None, 7, "a" * 39, "g" * 40, "a" * 40 + "\n"]
    wrong = [json.dumps(json.loads(record) | {"commit": name}) for name in commits]
    odd = [b"\xff\xfe\x00", b"[" * 99_999]
    for data in [b"", b"[]", b"{}", b"SECRET", *odd, *(w.encode() for w in wrong)]:
        setup.record.write_bytes(data)
        assert setup.refused("damaged")
    setup.record.write_bytes(record)
    first = progress.splitlines(keepends=True)[1]
    new = "0" * 64
    lines = [
        ["id", "SECRET", None, []],
        [1],
        1,
        None,
        [["id"], "keep", None, []],
        [new, "keep", None],
        [new, "keep", None, "clear answer"],
        [new, "keep", None, ["SECRET"]],
        [new, "keep", None, ["clear answer", "clear answer"]],
        [new, "keep", None, ["clear answer", "unclear answer"]],
        [new, "keep", None, [["clear answer"]]],
        [new, "keep", None, None],
        [new, "keep", "ValueError", []],
        [new, None, None, []],
        [new, None, "SECRET words", []],
        [new, None, "", []],
        [new, None, 7, []],
        [new, True, None, []],
    ]
    for line in (first, b"SECRET\n", b"\n", b"\xff\n", b"[" * 99_999 + b"\n") + tuple(
        json.dumps(line).encode() + b"\n" for line in lines
    ):
        setup.progress.write_bytes(progress + line + first)
        assert setup.refused("line 22 of final-score-progress.jsonl is damaged")
        assert "Remove it and all lines after it" in setup.err
    setup.progress.write_bytes(b"[]\n" + progress)
    assert setup.refused("line 1 of final-score-progress.jsonl is damaged")
    assert "same data as final-score.json" in setup.err
    # What the messages advise works.
    line = json.dumps(json.loads(record), separators=(",", ":")).encode()
    setup.progress.write_bytes(line + b"\n" + progress.split(b"\n", 1)[1])
    assert setup.run() == 0


def test_a_saved_email_that_is_not_in_the_test_set_is_refused(setup):
    setup.interrupt()
    asked = len(setup.asked)
    tuning = setup.corpus.tuning()[0].id
    with setup.progress.open("a") as file:
        file.write(json.dumps([tuning, "keep", None, []]) + "\n")
    assert setup.run() == 1
    assert "Refused: line 22 of" in setup.err
    assert len(setup.asked) == asked


def test_a_second_run_at_the_same_time_is_refused(setup):
    setup.interrupt()
    running = script.Progress(setup.corpus.root)
    assert setup.refused("another final run")
    running.close()
    assert setup.run() == 0


# Interrupted runs


@pytest.mark.parametrize("arguments", [(), ("--spam-at-most", "9")])
@pytest.mark.parametrize("committed", [False, True])
def test_a_resumed_run_gives_the_same_report(setup, committed, arguments):
    assert setup.run(*arguments) == 0
    expected, asked = setup.out, list(setup.asked)
    assert "unclear answer" in expected
    setup.forget()

    good = sum(message.label == "good" for message in setup.messages)
    setup.interrupt(1, *arguments)
    assert setup.out == ""
    if committed:
        commit(setup.repo, "The record")
    for stop in (7, 8, good + 2):
        setup.interrupt(stop, *arguments)
    assert setup.run(*arguments) == 0
    assert setup.out == expected
    assert setup.asked == asked  # each email once, in the same order


def test_an_email_that_always_breaks_the_model_is_an_error_after_3_tries(setup):
    broken = setup.break_on(10)
    assert setup.run() == 0
    assert len(setup.broken) == 3
    assert len(setup.asked) == len(setup.messages) - 1
    assert "Errors, counted as kept: ModelError 1" in setup.out
    assert "isn't valid" in setup.out
    assert "**pass**" not in setup.out
    assert setup.saved_errors() == broken
    first, setup.breaks_on = setup.out, []
    (setup.corpus.root / script.FINISHED).unlink()  # so that it reads all again
    assert setup.run() == 0
    assert setup.out == first  # it is final


@pytest.mark.parametrize("failures", [1, 2])
def test_an_email_that_works_on_another_try_is_no_error(setup, monkeypatch, failures):
    assert setup.run() == 0
    expected = setup.out
    setup.forget()
    confidence, left = local_model.confidence, [None] * failures

    def shaky(text):
        if text != script.MADE_UP_EMAIL and len(setup.asked) == 4 and left:
            left.pop()
            raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        return confidence(text)

    monkeypatch.setattr(local_model, "confidence", shaky)
    assert setup.run() == 0
    assert not left
    assert setup.out == expected


# The number of the last email is -1.
@pytest.mark.parametrize("numbers", [(10, 11), (10, 12, 14), (0,), (-1,), (-2, -1)])
def test_stubborn_emails_that_are_not_3_in_a_row_are_errors(setup, numbers):
    broken = setup.break_on(*numbers)
    assert setup.run() == 0
    assert setup.saved_errors() == broken
    assert len(setup.broken) == 3 * len(numbers)
    assert f"counted as kept: ModelError {len(numbers)}\n" in setup.out
    assert "isn't valid" in setup.out


@pytest.mark.parametrize("numbers", [(10, 11, 12), (0, 1, 2), (-3, -2, -1)])
def test_3_stubborn_emails_in_a_row_are_an_outage(setup, numbers):
    assert setup.run() == 0
    expected = setup.out
    setup.forget()
    setup.break_on(*numbers)
    for _ in range(2):  # each time, and none is ever saved
        assert setup.run() == 1
        assert "Stopped: the local model failed on 3 emails in a row." in setup.err
        assert setup.out == ""
        assert setup.saved_errors() == []
    setup.breaks_on = []
    assert setup.run() == 0
    assert setup.out == expected


def test_a_skipped_email_does_not_end_a_row_of_failures(setup, monkeypatch):
    """It never reaches the model, so it doesn't show that the model works."""
    setup.break_on(10, 12, 13)
    read, skipped = local_model.email_text, setup.messages[11].raw
    monkeypatch.setattr(
        local_model, "email_text", lambda raw: None if raw == skipped else read(raw)
    )
    assert setup.run() == 1
    assert "3 emails in a row" in setup.err
    assert setup.saved_errors() == []
    setup.breaks_on = []
    assert setup.run() == 0
    assert "too little text to send 1" in setup.out
    assert "Errors" not in setup.out


@pytest.mark.parametrize("failure", ["outage", "Ctrl-C"])
def test_an_interruption_while_an_error_waits_changes_nothing(
    setup, monkeypatch, failure
):
    broken = setup.break_on(10, 11)
    assert setup.run() == 0
    expected = setup.out
    setup.forget()
    if failure == "Ctrl-C":
        setup.failure = KeyboardInterrupt("SECRET")

    def stop_at_11(text):
        if setup.breaks_on[1] in text:  # number 10 has failed 3 times by now
            setup.down_after = len(setup.asked)
        return setup.confidence(text)

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "confidence", stop_at_11)
        assert setup.run() == (130 if failure == "Ctrl-C" else 1)
    assert len(setup.broken) == 3
    assert [line[0] for line in setup.saved()] == [m.id for m in setup.messages[:10]]
    setup.down_after = None
    assert setup.run() == 0
    assert setup.out == expected
    assert setup.saved_errors() == broken


# Empty and unclear answers


def test_empty_answers_from_the_start_do_not_use_up_the_only_try(setup, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(local_model, "confidence", lambda text: None)
        assert setup.refused("no clear answer to a made-up email")
    assert not setup.record.exists()
    assert setup.run() == 0


def test_an_unclear_answer_just_before_an_outage_is_not_believed(setup, monkeypatch):
    assert setup.run() == 0
    expected = setup.out
    unclear = [line[3] for line in setup.saved()].index(["unclear answer"])
    setup.forget()
    setup.interrupt(unclear)
    setup.failed, setup.down_after = False, unclear + 1
    confidence = setup.confidence

    def down_at_once(text):
        if len(setup.asked) == unclear + 1:
            setup.failed = True
        return confidence(text)

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "confidence", down_at_once)
        assert setup.run() == 1
    assert len(setup.saved()) == unclear
    setup.down_after = None
    assert setup.run() == 0
    assert setup.out == expected


def test_empty_answers_that_begin_during_the_run_are_an_outage(setup, monkeypatch):
    assert setup.run() == 0
    expected = setup.out
    setup.forget()

    def confidence(text):
        return setup.confidence(text) if len(setup.asked) < 9 else None

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "confidence", confidence)
        assert setup.run() == 1
    assert "Stopped: the local model gives no clear answer" in setup.err
    assert len(setup.saved()) == 9
    assert setup.run() == 0
    assert setup.out == expected


@pytest.mark.parametrize(
    ("symptom", "bad"),
    [("error", 1), ("error", 2), ("error", 3), ("error", 4)]
    + [("empty", 2), ("empty", 3), ("empty", 4)],
)
def test_a_model_that_restarts_is_waited_for(setup, monkeypatch, symptom, bad):
    """It fails on an email, and then on the made-up one 0 to 3 times."""
    assert setup.run() == 0
    expected, asked = setup.out, list(setup.asked)
    setup.forget()
    waits, left = [], [None] * bad

    def confidence(text):
        if len(setup.asked) == 9 and left:
            left.pop()
            if symptom == "error":
                raise local_model.ModelError(local_model.Problem.UNREACHABLE)
            return None
        return setup.confidence(text)

    monkeypatch.setattr(local_model, "confidence", confidence)
    monkeypatch.setattr(script, "HEALTH_WAIT_SECONDS", 7)
    monkeypatch.setattr(script.time, "sleep", waits.append)
    assert setup.run() == (1 if bad == 4 else 0)
    assert waits == [7] * min(bad - 1, 2)
    if bad == 4:
        assert len(setup.saved()) == 9
        assert setup.run() == 0
    assert setup.out == expected
    assert setup.asked == asked


def test_a_model_that_keeps_going_down_is_not_the_fault_of_the_email(
    setup, monkeypatch
):
    calls = []

    def confidence(text):
        if len(setup.asked) == 9:
            calls.append(text)
            if len(calls) % 3:  # the email, then the made-up one, and then it works
                raise local_model.ModelError(local_model.Problem.UNREACHABLE)
        return setup.confidence(text)

    with monkeypatch.context() as patch:
        patch.setattr(local_model, "confidence", confidence)
        assert setup.run() == 1
    assert "keeps going down" in setup.err
    assert setup.saved_errors() == []
    assert setup.run() == 0
    assert "Errors" not in setup.out


def test_a_new_ollama_version_stops_the_run_at_the_next_health_check(
    setup, monkeypatch
):
    setup.break_on(10)
    with monkeypatch.context() as patch:
        patch.setattr(
            local_model, "ollama_version", lambda: "2.0" if setup.broken else "1.0"
        )
        assert setup.run() == 1
    assert "Stopped: Ollama was 1.0 and is now 2.0." in setup.err
    assert setup.saved_errors() == []
    assert setup.run() == 0


def test_the_made_up_email_is_as_long_as_an_email_can_get():
    head = b"From: " + b"x" * 9_000 + b"\nSubject: " + b"y" * 9_000
    longest = email_text(head + b"\n\n" + b"z" * 9_000)
    assert len(script.MADE_UP_EMAIL.encode()) == len(longest.encode()) > 3_500


def test_an_outage_shows_a_reason_only_from_the_fixed_list(setup):
    setup.failure = local_model.ModelError(local_model.Problem.UNREACHABLE)
    setup.interrupt(5)
    assert "can't be used (Ollama can't be reached, or took too long)." in setup.err
    # run() checks that these are hidden.
    setup.failure = local_model.ModelError(local_model.Problem.REFUSED, "SECRET")
    setup.interrupt(5)
    assert "(Ollama refused the request)" in setup.err
    setup.failure = local_model.ModelError("SECRET")
    setup.interrupt(5)


def test_a_model_that_cannot_answer_does_not_use_up_the_only_try(setup):
    setup.failure = local_model.ModelError(local_model.Problem.REFUSED)
    setup.down_after, setup.failed = 0, True
    assert setup.refused("Ollama refused the request")
    assert not setup.record.exists()
    setup.down_after = None
    assert setup.run() == 0


@pytest.mark.parametrize("what", ["Ollama", "Python"])
def test_another_version_cannot_resume(setup, monkeypatch, what):
    setup.interrupt()
    with monkeypatch.context() as patch:
        if what == "Ollama":
            patch.setattr(local_model, "ollama_version", lambda: "2.0")
        else:
            patch.setattr(platform, "python_version", lambda: "2.0")
        assert setup.refused(f"with the same version of {what}. It was ")
        assert setup.err.endswith("and is now 2.0\n")
    assert setup.run() == 0


@pytest.mark.parametrize(
    ("reply", "version"),
    [
        ({"version": "0.40.14"}, "0.40.14"),
        ({}, "unknown"),
        ({"version": 1}, "unknown"),
        ({"version": "a b"}, "unknown"),
    ],
)
def test_the_version_of_ollama(monkeypatch, reply, version):
    asked = []
    monkeypatch.setattr(
        local_model, "_request", lambda *request: asked.append(request) or reply
    )
    assert local_model.ollama_version() == version
    assert asked == [("GET", "/api/version")]


def test_an_uncommitted_record_in_another_worktree_counts(setup, tmp_path):
    other = tmp_path / "an other"
    git(setup.repo, "worktree", "add", "-q", "--detach", str(other))
    (other / script.RECORD).write_text("{}")
    assert setup.refused("another worktree")
    (other / script.RECORD).unlink()
    assert setup.run() == 0


def test_a_record_made_elsewhere_while_reading_counts(setup, monkeypatch, tmp_path):
    other = tmp_path / "other"
    git(setup.repo, "worktree", "add", "-q", "--detach", str(other))
    start = script.Progress.start

    def start_late(self, run):
        (other / script.RECORD).write_text("{}")
        start(self, run)

    monkeypatch.setattr(script.Progress, "start", start_late)
    assert setup.run() == 1
    assert "just used by another run" in setup.err
    assert not setup.record.exists()
    assert setup.asked == []


def test_a_failed_progress_message_is_not_an_email_error(setup, monkeypatch):
    assert setup.run() == 0
    expected = setup.out
    setup.forget()
    write = tuning_script.os.write

    def broken(file, data):
        if data.startswith(b"Scoring"):
            raise BrokenPipeError
        return write(file, data)

    monkeypatch.setattr(tuning_script, "PROGRESS_SECONDS", 0)
    monkeypatch.setattr(tuning_script.os, "write", broken)
    assert setup.run() == 0
    assert setup.out == expected


@pytest.mark.parametrize(
    ("number", "words"),
    [
        (errno.ENOSPC, "Is the disk full?"),
        (errno.EPERM, "doesn't allow hard links"),
        (errno.ENOTSUP, "doesn't allow hard links"),
        (errno.EXDEV, "doesn't allow hard links"),
    ],
)
def test_a_failed_record_leaves_nothing_behind(setup, monkeypatch, number, words):
    def fail(*arguments):
        raise OSError(number, "SECRET")

    with monkeypatch.context() as patch:
        patch.setattr(script.os, "link", fail)
        assert setup.run() == 1
    assert words in setup.err
    assert git(setup.repo, "status", "--porcelain") == ""
    assert not list((setup.repo / ".git").glob("final-score*"))
    assert setup.run() == 0


def test_the_record_never_replaces_another_one(setup):
    setup.record.write_text("first")
    with pytest.raises(script.Refused):
        script.write_record({})
    assert setup.record.read_text() == "first"


def test_an_outage_is_not_saved_as_a_result(setup):
    setup.interrupt(5)
    assert setup.err.splitlines()[-1] == (
        "Stopped: the local model can't be used. Check Ollama, then give the same "
        "command again"
    )
    lines = setup.progress.read_text().splitlines()
    assert len(lines) == 1 + 5
    assert all(json.loads(line)[2] is None for line in lines[1:])


def test_ctrl_c_is_not_saved_as_a_result(setup):
    setup.failure = KeyboardInterrupt("SECRET")
    setup.down_after = 5
    assert setup.run() == 130
    assert setup.err.splitlines()[-1] == "Stopped by Ctrl-C"
    assert len(setup.progress.read_text().splitlines()) == 1 + 5
    setup.down_after = None
    assert setup.run() == 0


def test_half_a_line_from_a_crash_is_scored_again(setup):
    assert setup.run() == 0
    expected = setup.out
    data = setup.progress.read_bytes()
    setup.progress.write_bytes(data[:-10])
    asked = len(setup.asked)
    assert setup.run() == 0
    assert setup.out == expected
    assert len(setup.asked) == asked + 1
    assert setup.progress.read_bytes() == data


def test_a_crash_before_the_record_does_not_use_up_the_only_try(setup, monkeypatch):
    def crash(run):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(script, "write_record", crash)
        assert setup.run() == 130
    assert setup.progress.exists()
    assert not setup.record.exists()
    assert setup.run() == 0
    assert setup.record.exists()


def test_a_full_disk_stops_the_run_and_is_not_an_email_error(setup, monkeypatch):
    def full(*arguments):
        raise OSError("SECRET")

    with monkeypatch.context() as patch:
        patch.setattr(script.Progress, "save", full)
        assert setup.run() == 1
    assert "Is the disk full?" in setup.err
    assert setup.out == ""
    assert setup.run() == 0


def test_changed_code_cannot_resume(setup):
    setup.interrupt()
    code = setup.repo / "code.py"
    code.write_text("changed")
    assert setup.refused("has changed")
    commit(setup.repo)
    assert setup.refused("has changed")
    code.write_text("")
    commit(setup.repo)
    assert setup.run() == 0  # the same code again


def test_a_new_file_next_to_the_record_cannot_resume(setup):
    setup.interrupt()
    commit(setup.repo)
    (setup.repo / "new.py").write_text("")
    assert setup.refused("has changed")


# An email that the filter fails on


def test_an_email_error_is_final_and_counts_the_same_after_a_resume(setup, monkeypatch):
    calls = []

    def failing(raw):
        calls.append(raw)
        if len(calls) <= 3:
            raise ValueError(raw.decode())
        if len(calls) == 4:
            return raw.decode()
        return Decision(Verdict.UNSURE, raw.decode())

    monkeypatch.setitem(FILTERS, "failing", failing)
    assert setup.run(name="failing") == 0
    assert "Errors, counted as kept: InvalidDecision 1, ValueError 3" in setup.out
    assert "isn't valid" in setup.out
    first, count = setup.out, len(calls)
    assert setup.run(name="failing") == 0
    assert setup.out == first
    assert len(calls) == count


# Privacy


def test_the_files_hold_ids_verdicts_and_kinds_only(setup):
    setup.interrupt(30)
    assert setup.run() == 0
    record, progress = (data.decode() for data in setup.files())
    assert "SECRET" not in record + progress
    assert "example.com" not in record + progress
    header, *lines = map(json.loads, progress.splitlines())
    assert header == json.loads(record)
    assert {line[0] for line in lines} == {m.id for m in setup.messages}
    assert len(lines) == len(setup.messages)
    for _, verdict, error, model in lines:
        assert verdict in ("filter", "unsure")
        assert error is None
        assert model in (["clear answer"], ["unclear answer"])


def test_the_program_survives_being_killed_and_stays_silent(tmp_path):
    """The real program, killed without warning, from a copy with made-up files."""
    corpus = make_corpus(tmp_path)
    copy = tmp_path / "copy"
    ignore = shutil.ignore_patterns("__pycache__")
    for name in ("inbox_guard", "scripts"):
        shutil.copytree(ROOT / name, copy / name, ignore=ignore)
    git(copy, "init", "-q")
    commit(copy)
    driver = """
import os, runpy, signal, sys
sys.path.insert(0, {copy!r})
from pathlib import Path
from inbox_guard import datasets
from inbox_guard.datasets import DataFile
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
datasets.load_final_test_set_to_score_once.__defaults__ = (
    None, {files!r}, Path({lock!r}))
seen = []
def noisy(raw):
    seen.append(raw)
    if len(seen) == {kill_at}:
        os.kill(os.getpid(), signal.{signal})
    print(raw)
    os.write(2, raw)
    return Decision(Verdict.UNSURE, raw.decode())
FILTERS["noisy"] = noisy
runpy.run_path({script!r}, run_name="__main__")
"""

    def run(kill_at, signal="SIGKILL"):
        code = driver.format(
            copy=str(copy),
            files=tuple(corpus.files),
            lock=str(corpus.lock),
            kill_at=kill_at,
            signal=signal,
            script=str(copy / "scripts" / "score_final.py"),
        )
        done = subprocess.run(
            [sys.executable, "-B", "-c", code, "noisy", "--use-the-only-try"]
            + ["--datasets", str(corpus.root)],
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
        assert "SECRET" not in done.stdout + done.stderr
        assert "Traceback" not in done.stderr
        return done

    assert run(10).returncode == -9
    assert run(10, "SIGINT").returncode == 130
    resumed = run(0)
    assert resumed.returncode == 0, resumed.stderr
    assert "Resuming, with 18 emails done" in resumed.stderr
    (copy / script.RECORD).unlink()
    (corpus.root / script.PROGRESS).unlink()
    assert run(0).stdout == resumed.stdout


# Tests can't reach the real final test set


@pytest.fixture
def real_names(tmp_path):
    """A folder with a file named like a real one. That is enough to be refused."""
    (tmp_path / datasets.FILES[-1].name).write_bytes(b"made up")
    return tmp_path


def test_no_test_can_load_the_real_final_test_set(real_names, monkeypatch):
    load = datasets.load_final_test_set_to_score_once
    with pytest.raises(AssertionError, match="real final test set"):
        load(real_names)
    monkeypatch.setattr(load, "__defaults__", (real_names, *load.__defaults__[1:]))
    with pytest.raises(AssertionError, match="real final test set"):
        load()


def test_the_script_itself_cannot_reach_it_from_a_test(real_names, monkeypatch, capfd):
    repo = real_names / "repo"  # not the real one, which has a record some day
    repo.mkdir()
    monkeypatch.setattr(datasets, "REPO", repo)
    monkeypatch.setattr(script, "identify_run", lambda *_: ({}, False))
    arguments = ["headers", "--use-the-only-try", "--datasets", str(real_names)]
    assert script.main(arguments) == 1
    assert capfd.readouterr().err.splitlines()[-1] == "Failed: AssertionError"
    assert not (repo / script.RECORD).exists()
