import re
import subprocess
from datetime import date

import pytest

from inbox_guard import datasets
from inbox_guard.decision import Decision, Verdict
from inbox_guard.filters import FILTERS
from scripts import score as script
from tests.test_datasets import Corpus, mail, tar_bytes

# Made-up words without digits, so that each email is in a group of its own.
WORDS = [a + b for a in "abcdefgh" for b in "abcdefgh"]


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    """A made-up datasets folder, which the script reads in place of the real files."""
    corpus = Corpus(tmp_path)
    for label in ("good", "spam"):
        members = {
            word: mail(f"SECRET {label} {word}", f"SECRET {label} {word}")
            for word in WORDS
        }
        corpus.add(f"{label}.tar", tar_bytes(members), label=label, source=label)
    load = datasets.load_tuning
    monkeypatch.setattr(
        datasets, "load_tuning", lambda root: load(root, corpus.files, corpus.lock)
    )
    return corpus


def run(corpus, *arguments, name="keep-everything"):
    return script.main([name, "--datasets", str(corpus.root), *arguments])


def test_the_baseline_keeps_everything_and_names_itself(corpus, capsys):
    tuning = corpus_labels(corpus)
    assert run(corpus) == 0
    out = capsys.readouterr().out
    assert out.startswith("## Filter: keep-everything\n\nSplit: tuning\n")
    assert f"Scored: {tuning['good']} good and {tuning['spam']} spam" in out
    assert f"0 of {tuning['good']}, 0.00%" in out
    assert f"0 of {tuning['spam']}, 0.00%" in out


def corpus_paths(corpus):
    return corpus.root, corpus.files, corpus.lock


def corpus_labels(corpus):
    labels = [message.label for message in datasets.load_tuning(corpus.root)]
    assert 0 < len(labels) < 2 * len(WORDS)  # the rest is in the test set
    return {label: labels.count(label) for label in ("good", "spam")}


def test_the_script_never_loads_the_final_test_set(corpus, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the final test set was loaded")

    monkeypatch.setattr(datasets, "load_final_test_set_to_score_once", refuse)
    splits = []
    load = datasets._load
    monkeypatch.setattr(
        datasets,
        "_load",
        lambda split, *rest: splits.append(split) or load(split, *rest),
    )
    seen = []
    monkeypatch.setitem(
        FILTERS, "spy", lambda raw: seen.append(raw) or Decision(Verdict.KEEP, "")
    )
    assert run(corpus, name="spy") == 0
    assert run(corpus, "--spam-at-most", "3", name="spy") == 0
    assert splits == ["tuning", "tuning"]
    held_back = {m.raw for m in load("test", *corpus_paths(corpus), datasets.Counts())}
    assert held_back
    assert not held_back & set(seen)


def test_the_script_has_no_option_for_another_split(capsys):
    with pytest.raises(SystemExit):
        script.main(["--help"])
    options = set(re.findall(r"--[a-z-]+", capsys.readouterr().out))
    assert options == {"--help", "--spam-at-most", "--datasets"}


def test_spam_can_be_sampled(corpus, capsys):
    assert run(corpus, "--spam-at-most", "3") == 0
    out = capsys.readouterr().out
    assert "**This is a sample** of the spam, with at most 3 messages" in out
    assert f"Scored: {corpus_labels(corpus)['good']} good and 3 of " in out


@pytest.mark.parametrize("limit", ["0", "-1", "many"])
def test_a_bad_limit_is_refused(corpus, limit):
    with pytest.raises(SystemExit) as stopped:
        run(corpus, "--spam-at-most", limit)
    assert stopped.value.code


def test_an_unknown_filter_is_a_one_line_error(corpus, capsys):
    assert run(corpus, name="no-such-filter") == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == "Failed: unknown filter. Use one of: keep-everything\n"


def test_a_dataset_problem_is_a_one_line_error(corpus, capsys):
    (corpus.root / "good.tar").unlink()
    assert run(corpus) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err.splitlines()[-1].startswith("Failed: good.tar is missing")
    assert str(corpus.root) not in err


def test_progress_is_counts_on_stderr_and_nothing_private_is_printed(
    corpus, capsys, monkeypatch
):
    def crash(raw):
        raise RuntimeError(raw)

    monkeypatch.setattr(script, "PROGRESS_SECONDS", 0)
    monkeypatch.setitem(FILTERS, "crash", crash)
    assert run(corpus, name="crash") == 0
    out, err = capsys.readouterr()
    total = sum(corpus_labels(corpus).values())
    assert err.splitlines()[-1] == f"Scoring email {total}"
    assert "Scoring" not in out
    assert "isn't valid" in out
    for private in ("SECRET", "example.com", str(corpus.root)):
        assert private not in out + err


@pytest.mark.parametrize(
    ("status", "words"),
    [("", "no uncommitted changes"), (" M a.py", "with uncommitted changes")],
)
def test_the_run_line_says_which_code_was_used(monkeypatch, status, words):
    answers = {"rev-parse": "abc1234", "status": status}
    monkeypatch.setattr(script, "_git", lambda command, *rest: answers[command])
    assert script.describe_run() == f"Run: {date.today()}, commit abc1234, {words}"


def test_a_missing_git_does_not_stop_the_run(monkeypatch):
    def fail(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", fail)
    assert script.describe_run() == f"Run: {date.today()}, commit unknown"
